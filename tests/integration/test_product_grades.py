from contextlib import closing
from types import SimpleNamespace
import sqlite3
import unittest
import pytest
from management.catalog.products import assess, enforce, protect_difference, rules
from platform_core.resource_acl import default, USE
from platform_core.storage import DomainError
from execution.query.engine import analysis_sql
from tests.integration import test_portal


@pytest.mark.parametrize("account", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("grade", [1, 2, 3, 4, 5])
def test_matrix(account, grade):
    rights = default(account, grade)
    assert ("view" in rights) == (account == 5 or grade <= min(account, 2) or grade == 3 and account == 4)
    assert ("sandbox" in rights) == (account == 5 or (grade < 5 and grade <= account + 2))
    assert ("discover" in rights) == (account + 2 >= grade)
    runtime = SimpleNamespace(management=SimpleNamespace(store=SimpleNamespace(get=lambda *_: None)))
    result = assess(
        runtime,
        {"output_mode": "object"},
        dict(level=grade),
        rights,
        dict(level=account),
        sandbox=True,
        grouped=True,
    )
    assert result["allowed"] == (grade < 5 and account >= [0, 1, 2, 3, 3][grade])
    assert result["minimum"] == [0, 0, 0, 5, 10, 20][grade]


def test_products():
    runtime = SimpleNamespace(management=SimpleNamespace(store=SimpleNamespace(get=lambda *_: None)))
    plan = {"output_mode": "object"}

    def access(rights, **grade):
        return assess(runtime, plan, dict(level=4, **grade), rights, dict(level=2), sandbox=True)

    assert access(USE)["allowed"]
    assert not access(USE, identity=True)["allowed"]
    assert not access(USE, filtered=True)["allowed"]
    assert not access(USE, sources=["one", "two"])["allowed"]
    assert access(USE | {"summary"}, filtered=True)["allowed"]
    assert not access({"summary"})["allowed"]
    assert enforce(
        dict(columns=["group", "count"], rows=[["a", 3], ["b", 11], ["c", 12]]),
        {"output_mode": "aggregate"},
        10,
    )["rows"] == [["c", 12]]


def test_subject_and_complement():
    calc = {"table": "t", "groups": ["g"], "measures": []}
    fields = {k: dict(parent_id="t", name=k) for k in ("g", "patient_id")}
    sql = analysis_sql(
        calc,
        fields,
        {k: "s." + k for k in fields},
        "observations s",
        [],
        10,
        200,
        SimpleNamespace(expression=lambda f, col, b: col),
        [],
    )
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE observations(g TEXT, patient_id TEXT)")
        db.executemany(
            "INSERT INTO observations VALUES (?,?)",
            [("A", "one")] * 50 + [(g, str(i)) for g, n in [("B", 10), ("C", 13)] for i in range(n)],
        )
        assert db.execute(sql).fetchall() == [("C", 13)]


class PolicyTest(unittest.TestCase):
    setUp = test_portal.PortalTest.setUp
    tearDown = test_portal.PortalTest.tearDown
    post = test_portal.PortalTest.post

    def test_floors_and_policy(self):
        path = "/api/portal/data-access/"
        center = lambda: self.post(path + "center", {})
        initial = center()
        table = initial["tables"][0]
        args = dict(source=table["source"], table=table["table"], level=4, version=0)
        self.post(path + "floor", args)
        assert all(
            f["level"] >= 4
            for f in center()["fields"]
            if f["meta"]["table"] == table["table"] and f["meta"]["source"] == table["source"]
        )
        self.post(path + "floor", {**args, "level": 1, "version": 1})
        initial_rule = initial["policies"]["4"]
        policy = dict(
            level=4,
            version=initial_rule["version"],
            flags=initial_rule["flags"],
            products=dict(minimum=15, total=3, grouped=4),
        )
        self.post(path + "policy", policy)
        assert rules(self.m.store, 4)["minimum"] == 15
        response = self.client.post(
            path + "policy",
            json={**policy, "products": dict(minimum=4, total=1, grouped=1)},
            headers={"X-Demo-Role": "platform"},
        )
        assert response.status_code == 422
        assert response.json()["category"] == "input" or response.json()["category"] == "threshold"

    def test_count_difference(self):
        plan = dict(
            output_mode="aggregate",
            execution_policy=dict(calculation=dict(table="t", kind="analysis", groups=["field"])),
        )

        def release(n):
            return protect_difference(
                self.e.store, "actor", plan, {}, dict(columns=["field", "count"], rows=[["group", n]]), 10
            )

        release(100)
        release(100)
        with self.assertRaises(DomainError):
            release(101)
        release(110)


def test_subject_minimum_in_sandbox():
    from management.catalog.products import check_subjects

    with pytest.raises(DomainError, match="独立主体"):
        check_subjects(dict(columns=["patient_id"], rows=[["x"]] * 50), 10)
    check_subjects(dict(columns=["person_id"], rows=[[i] for i in range(10)]), 10)
