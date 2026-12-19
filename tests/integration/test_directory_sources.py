import io, json, time, zipfile
from unittest.mock import patch
import pytest
from fastapi.testclient import TestClient
from platform_core.bootstrap import create_app

BASE = "/api/management/data-sources/directories"


@pytest.fixture
def client(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    with patch("medsim.DATA_DIR", data), TestClient(
        create_app(tmp_path / "control", start_runtime=False),
        headers={"X-Demo-Role": "platform"},
    ) as c:
        yield c, data


def scan(c, url, params=None):
    res = c.post(url + "/scan", json=params or {})
    assert res.status_code == 200, res.text
    for _ in range(100):
        s = c.get(BASE).json()["items"][0]
        if s["phase"] != "扫描中":
            return s
        time.sleep(0.02)
    pytest.fail("scan timed out")


def packet(files):
    header = json.dumps([[k, len(v)] for k, v in files.items()]).encode()
    return dict(
        content=len(header).to_bytes(4, "big") + header + b"".join(files.values()),
        headers={"content-type": "application/octet-stream"},
    )


def test_upload(client):
    c, root = client
    assert c.get(BASE, headers={"X-Demo-Role": "provider"}).status_code == 403
    r = c.post(BASE, json=dict(kind="upload", name="test", merge=True, archives=True))
    assert r.status_code == 200, r.text
    url = BASE + "/" + r.json()["id"]
    assert c.post(url + "/batch", **packet({"../bad": b"a"})).is_error
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("nested/data.csv", "a,b\n1,2\n")
    files = {
        "a/air_part01.csv": b"id,t\n01,1\n",
        "a/air_part02.csv": b"id,t\n02,3\n",
        "bad.jpg": b"bad",
        "test.zip": buf.getvalue(),
    }
    assert c.post(url + "/batch", **packet(files)).is_success
    assert c.post(url + "/scan", json={"expected": 5}).is_error
    s = scan(c, url, {"expected": 4})
    assert (s["files"], s["errors"], len(s["tables"])) == (5, 1, 3), s
    assert any(t["rows"] == 2 for t in s["tables"])
    assert c.post(url + "/publish", json={}).is_success
    assert scan(c, url)["phase"] == "已发布"


def test_refresh(client):
    c, root = client
    d = root / "demo"
    d.mkdir()
    (d / "skip").mkdir()
    (d / "skip" / "a.csv").write_text("id\n01")
    (d / "a.csv").write_text("id,v\n03,4")
    (d / "b.csv").write_text("id,v\n04,6")
    (d / "link").symlink_to(root)
    sid = c.post(
        BASE, json=dict(kind="server", name="test", path="demo", exclude="skip/*")
    ).json()["id"]
    url = BASE + "/" + sid
    s = scan(c, url)
    assert s["files"] == 2, s
    assert c.post(url + "/publish", json={}).is_success
    catalog = c.app.state.runtime.management.catalog
    assert len(catalog.sources.adapters()[sid].snapshot()["tables"]) == 3
    (d / "a.csv").write_text("id,v\n03,5")
    s = scan(c, url)
    assert s["phase"] == "已发布" and s["changed"] == 1, s
    (d / "b.csv").unlink()
    assert scan(c, url)["phase"] == "待发布"
    assert len(catalog.sources.adapters()[sid].snapshot()["tables"]) == 3
    (d / "a.csv").unlink()
    assert scan(c, url)["phase"] == "失败"
    assert len(catalog.sources.adapters()[sid].snapshot()["tables"]) == 3


def test_github_archive_paths():
    import tarfile
    from contextlib import contextmanager
    from management.catalog.directory_inputs import github

    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as tar:
        for path in [
            "repo-abc/root.csv",
            "repo-abc/input/t.csv",
            "repo-abc/input/子表/a.csv",
        ]:
            info = tarfile.TarInfo(path)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"abc"))

    @contextmanager
    def response(method, url, **options):
        from types import SimpleNamespace

        assert url.startswith("https://codeload.github.com/test/sample/tar.gz/")
        yield SimpleNamespace(status_code=200, iter_bytes=lambda: [stream.getvalue()])

    with patch("httpx.stream", response):
        repo = "https://github.com/test/sample"
        assert len(dict(github(dict(path=repo)))) == 3
        assert dict(github(dict(path=repo + "/tree/main/input"))) == {
            "t.csv": b"abc",
            "子表/a.csv": b"abc",
        }


def test_remote_paths(client):
    from contextlib import contextmanager
    from management.catalog.directory_inputs import entries

    c, root = client
    catalog = c.app.state.runtime.management.catalog

    @contextmanager
    def objects(endpoint, config):
        yield [("a.csv", 3, "v1"), ("sub/b.csv", 3, "v2")], lambda key, v: b"abc"

    cfg = dict(kind="remote", recursive=False, include=[], exclude=[], archives=False)
    for kind in ("s3", "sftp"):
        with patch.object(
            catalog.connected, "config", return_value=({"kind": kind}, {})
        ), patch("management.catalog.directory_inputs." + kind + "_objects", objects):
            assert list(entries(catalog, cfg, root)) == [("a.csv", b"abc")]
    cfg.update(kind="cloud", username="u", secret="p", path="folder")
    with patch(
        "external_sources.list_directory",
        return_value={
            "items": [dict(name="file.csv", path="folder/file.csv", directory=False)],
            "limit": 1000,
        },
    ), patch("external_sources.fetch", return_value=b"abc"):
        assert list(entries(catalog, cfg, root)) == [("file.csv", b"abc")]


@pytest.mark.parametrize("keep", [False, True])
def test_selective_live_read(client, keep):
    from management.catalog.live_read import scoped, query_path
    from management.catalog.sources import SQLiteSource
    from contextlib import closing

    c, root = client
    folder = root / "remote"
    folder.mkdir()
    data = folder / "a.csv"
    data.write_text("id,v\n01,9")
    (folder / "b.csv").write_text("other\n123")
    sid = c.post(
        BASE, json=dict(kind="server", name="live", path="remote", keep_snapshot=keep)
    ).json()["id"]
    url = BASE + "/" + sid
    assert scan(c, url)["phase"] == "待发布"
    assert c.post(url + "/publish", json={}).is_success
    rt = c.app.state.runtime
    catalog = rt.management.catalog
    reg = catalog.store.require("source", sid)
    table = next(
        t["name"]
        for t in catalog.objects(kind="table", source_id=sid)
        if t["meaning"] == "a.csv"
    )
    assert SQLiteSource(root / reg["path"]).snapshot()["tables"][table]["rows"] == int(
        keep
    )
    data.write_text("id,v\n01,37")
    field = next(
        f for f in catalog.objects(source_id=sid, kind="field") if f["name"] == "v"
    )
    catalog.annotate(
        field["id"],
        dict(expected_version=field["version"], classification="public"),
        "demo-platform",
    )
    queries = rt.execution.queries
    view = queries.define(
        {"fields": [field["id"]], "output_mode": "object"}, "demo-platform"
    )
    paths = []

    @scoped
    def check():
        temp = query_path(catalog, reg, {table})
        paths.append(temp)
        with closing(SQLiteSource(temp).connection()) as db:
            assert db.execute("select v from " + table).fetchall() == [(37,)]
        assert queries.execute(view, "object", fresh=True)[0]["rows"] == [[37]]

    check()
    assert not paths[0].exists()
    data.write_text("id,v\n01,48")
    assert queries.execute(view, "object", fresh=True)[0]["rows"] == [[48]]
    data.unlink()
    from platform_core.storage import DomainError

    with pytest.raises(DomainError):
        queries.execute(view, "object", fresh=True)
    if keep:
        assert queries.execute(view, "object", previous=True)[0]["rows"] == [[9]]
    else:
        with pytest.raises(DomainError):
            queries.execute(view, "object", previous=True)


def test_github_selective_pinned_read():
    from management.catalog.live_read import github_payloads
    import httpx

    calls = []
    sha = "a" * 40

    def response(req):
        calls.append(req.url.path)
        if req.url.host == "github.com":
            return httpx.Response(200, text="0042" + sha + " refs/heads/main\n")
        return httpx.Response(200, content=b"abc")

    versions = {}
    cfg = dict(path="https://github.com/sample/project/tree/main/input")
    client = httpx.Client(transport=httpx.MockTransport(response))
    with patch("httpx.Client", return_value=client):
        assert dict(github_payloads(cfg, ["one.csv", "two.csv"], versions)) == {
            "one.csv": b"abc",
            "two.csv": b"abc",
        }
    assert calls[1:] == [
        "/sample/project/" + sha + "/input/" + file for file in ["one.csv", "two.csv"]
    ]
