import unittest
from unittest.mock import patch
from tests.integration import test_grading
from execution.analysis_flow import validate
from execution.analysis_ops import OPS, execute
from platform_core.storage import DomainError


class AnalysisTest(unittest.TestCase):
    setUp = test_grading.GradeTest.setUp
    tearDown = test_grading.GradeTest.tearDown
    post = test_grading.GradeTest.post
    query = test_grading.GradeTest.query
    sample = test_grading.GradeTest.sample

    def test_clean_version(self):
        test_grading.GradeTest.more_rows(self)
        path, delivery, _ = self.sample()
        body = {"delivery_id": delivery["delivery_id"]}
        product = self.post(path + "/dataset-quality/auto", body)
        body["product"] = product["id"]
        version = self.post(path + "/version-table", body)
        self.assertEqual(version["rows"], product["report"]["after"]["rows"])
        self.assertEqual(
            self.post(path + "/version-table", {**body, "export": True})["rows"], version["preview"]
        )
        report = self.post(path + "/version-table", {**body, "export": True, "report": True})["report"]
        self.assertEqual(report["after"]["rows"], version["rows"])
        base = path + "/analysis/"
        plan = self.post(base + "plan", {**body, "goal": "整行去重", "cleaning": True})
        impact = self.post(base + "impact", {**body, **plan})
        self.assertEqual(impact["before"], version["rows"])
        out = self.post(base + "run", {**body, **plan, "confirmed": True})
        table = self.post(
            base + "export",
            {**body, "run_id": out["id"], "revision": plan["revision"], "confirmed": True, "format": "table"},
        )
        self.assertEqual(len(table["rows"]), impact["after"])
        from fastapi.testclient import TestClient
        from io import BytesIO
        import openpyxl

        accounts = self.app.state.accounts
        accounts.register_account("demo-platform", "Fixture-Analysis-Only!", "测试交付")
        accounts.update_account("demo-platform", level=5)
        token, _ = accounts.authenticate("demo-platform", "Fixture-Analysis-Only!")
        with TestClient(self.app, client=("127.0.0.1", 20001), cookies={"mf_session": token}) as owner:
            task = owner.post(base + "submit", json={**body, **plan, "confirmed": True}).json()
            status = owner.post(base + "status", json={**body, "job": task["job"]}).json()
            self.assertEqual(status["status"], "done", status)
            opts = owner.post(base + "options", json=body).json()
            skill = next(s for s in opts["skills"] if s["id"] == "smart-analysis")
            report = owner.post(
                base + "skill",
                json={
                    **body,
                    "run_id": status["run_id"],
                    "skill": "smart-analysis",
                    "skill_version": skill["version"],
                },
            )
            self.assertEqual(report.json()["row_count"], impact["after"])
            self.assertIn("relations", report.json()["insight"])
            link = owner.post(
                path + "/download-link",
                json={"delivery_id": delivery["delivery_id"], "analysis_id": out["id"]},
            )
            self.assertEqual(link.status_code, 200, link.text)
            self.assertTrue(link.json()["requires_login"])
            response = owner.get(link.json()["url"])
            self.assertEqual(response.status_code, 200)
            book = openpyxl.load_workbook(BytesIO(response.content))
            self.assertEqual(len(book.worksheets), 1)
            self.assertEqual(book.active.max_row, len(table["rows"]) + 1)

    def test_confirmed_graph(self):
        test_grading.GradeTest.more_rows(self)
        path, delivery, _ = self.sample()
        self.assertTrue(delivery["can_build_dataset"] and delivery["can_research"])
        self.assertTrue(delivery["grading"]["channels"]["sandbox"])
        base = path + "/analysis/"
        body = {"delivery_id": delivery["delivery_id"]}
        options = self.post(base + "options", body)
        x, y = options["columns"]
        steps = [
            {"op": "dedup", "fields": [], "input": 0},
            {"op": "quality", "fields": [], "input": 1},
            {"op": "group", "fields": [x, y], "input": 1},
        ]
        with patch("execution.analysis_flow.IntakeLLM.complete_json", return_value={"steps": steps}) as llm:
            plan = self.post(base + "plan", {**body, "goal": "去重、检查质量并分组统计"})
            self.assertNotIn('"rows"', str(llm.call_args))
        request = {**body, **plan, "confirmed": True}
        denied = self.client.post(
            base + "run", json={**request, "steps": steps[:1]}, headers={"X-Demo-Role": "platform"}
        )
        self.assertNotEqual(denied.status_code, 200)
        result = self.post(base + "run", request)
        self.assertEqual(result["records"][2]["columns"], plan["schemas"][3])
        self.assertEqual(result["records"][1]["rows"], 2)

        import base64, io, openpyxl

        data = self.post(base + "export", {**request, "run_id": result["id"]})
        book = openpyxl.load_workbook(io.BytesIO(base64.b64decode(data["xlsx"])))
        self.assertEqual(len(book.worksheets), 3)
        self.assertEqual([c.value for c in book.worksheets[-1][1]], plan["schemas"][3])
        admin = "/api/portal/data-access/"
        row = next(f for f in self.post(admin + "center", {})["fields"] if f["meta"]["field"] == "value")
        self.post(
            admin + "change", {"id": row["id"], "level": 3, "version": row["version"], "note": "review"}
        )
        for endpoint in ("run", "export"):
            denied = self.client.post(
                base + endpoint, json={**request, "run_id": result["id"]}, headers={"X-Demo-Role": "platform"}
            )
            self.assertEqual(denied.status_code, 403)

    def test_replay_branch_and_service(self):
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(self.data / "his.db")) as db, db:
            db.executemany("INSERT INTO observations VALUES ('A',?,'2026-01-05')", [(5,), (6,)])
        path, d, _ = self.sample()
        url = path + "/analysis/"

        def post(op, **body):
            return self.post(url + op, dict(delivery_id=d["delivery_id"], **body))

        def run(parent, steps):
            plan = post("plan", parent=parent, steps=steps)
            return post("run", parent=parent, confirmed=True, **plan)["id"]

        a = run("", [dict(input=0, op="dedup", fields=[])])
        b = run(a, [dict(input=0, op="count", fields=["cohort"])])
        c = run(a, [dict(input=0, op="report", fields=[])])
        self.assertEqual(post("page", run_id=b)["rows"], 1)
        self.assertEqual(post("page", run_id=c)["columns"][0], "字段")
        post("save", run_id=b, name="test")
        opts = post("options")
        self.assertEqual(sum(i["parent"] == a for i in opts["history"]), 2)
        again = run("", opts["services"][0]["steps"])
        self.assertEqual(post("page", run_id=again), post("page", run_id=b))

        comparison = run(
            "",
            [
                dict(op="dedup", input=0, fields=[]),
                dict(op="count", input=0, fields=["cohort"]),
                dict(op="compare", input=1, right=2, fields=[]),
            ],
        )
        self.assertEqual(post("page", run_id=comparison)["preview"][0][1:3], [6, 1])

    def test_invalid_graph(self):
        for step in [
            dict(op="quality", fields=[], input=1),
            dict(op="compare", fields=[], input=0, right=1),
            dict(op="sql", fields=[], input=0),
            dict(op="ratio", fields=["x", "hidden"], input=0),
        ]:
            with self.assertRaises(DomainError):
                validate([step], ["x"])


def test_operator_contracts():
    import base64
    import io
    from PIL import Image

    image = io.BytesIO()
    Image.new("L", (2, 2), 120).save(image, format="PNG")
    encoded = base64.b64encode(image.getvalue()).decode()
    cols = ["a", "b", "group", "period", "day", "text", "img"]
    rows = [
        [i + 1, i % 7, i % 2, (i // 2) % 2, f"2025-01-{i+1:02d}", "climate science", encoded]
        for i in range(24)
    ]
    cases = {
        "quality": [],
        "dedup": [],
        "trim": ["text"],
        "latest": ["group", "day"],
        "date_iso": ["day"],
        "remove_columns": ["img"],
        "group_median": ["group", "a"],
        "count": ["group"],
        "group": ["group", "a"],
        "welch": ["group", "a"],
        "monthly": ["day", "a"],
        "rolling": ["day", "a"],
        "trend": ["day", "a"],
        "classify": ["a", "group"],
        "did": ["group", "period", "a"],
        "contribution": ["group", "period", "a"],
        "image": ["img"],
        "keywords": ["text"],
        "text_group": ["day"],
        "cohort": ["group", "day"],
        "retention": ["a", "day"],
        "lag": ["day", "a"],
        "anova": ["group", "a"],
        "drift": ["period", "a"],
    }
    for op, spec in OPS.items():
        step = dict(op=op, input=0, fields=cases.get(op, cols[: spec[1]]))
        if op == "optimize":
            step["budget"] = 10
        schema = validate([step], cols)[1]
        result = execute({"columns": cols, "rows": rows}, [step])[0]
        assert result["columns"] == schema and result["rows"] > 0, op


def test_numerical_results():
    cols = ["cost", "gain"]
    rows = [[4, 6], [3, 5], [3, 5]]
    record = execute(dict(columns=cols, rows=rows), [dict(op="optimize", input=0, fields=cols, budget=6)])[0]
    assert [r[-1] for r in record["preview"]] == [False, True, True]
    cols = ["treatment", "post", "value"]
    rows = [[0, 0, 1], [0, 1, 3], [1, 0, 2], [1, 1, 9]] * 5
    assert (
        execute(dict(columns=cols, rows=rows), [dict(op="did", input=0, fields=cols)])[0]["preview"][0][-1]
        == 5
    )


def test_cleaning_operators():
    rows = [
        ["A", 1, "2026-01-02"],
        ["A", None, "2026-01-03"],
        ["A", 5, "2026-01-03"],
        ["B", None, "2026-01-02"],
    ]
    source = dict(columns=["group", "value", "day"], rows=rows)
    steps = [
        dict(op="group_median", fields=["group", "value"], input=0),
        dict(op="latest", fields=["group", "day"], input=1),
    ]
    result = execute(source, steps, page=0)
    assert result["rows"] == 3
    assert result["preview"][0][1] == 3
    assert result["preview"][0][-1] is True
    assert result["preview"][-1][1] is None
    assert result["gaps"][1] == 1
