"""Per-query source reads. Only file metadata survives the read scope."""

import contextvars
import functools
import json
import re
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
import httpx
from platform_core.storage import DomainError
from management.catalog.sources import SQLiteSource, SourceUnavailable, sql_identifier

_scope = contextvars.ContextVar("live_files", default=None)


def scoped(fn):
    @functools.wraps(fn)
    def call(*args, **kwargs):
        if _scope.get() is not None:
            return fn(*args, **kwargs)
        with tempfile.TemporaryDirectory(prefix="fabric-read-") as root:
            token = _scope.set((Path(root), {}))
            try:
                return fn(*args, **kwargs)
            finally:
                _scope.reset(token)

    return call


def virtual(reg):
    return (
        reg
        and reg.get("connector") == "sqlite"
        and bool(
            reg.get("server_path")
            or reg.get("directory_job")
            or reg.get("origin")
            or reg.get("managed_connector")
        )
    )


def metadata_only(path, index=None):
    with closing(sqlite3.connect(path)) as db:
        db.execute("pragma secure_delete=on")
        for (name,) in db.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        ).fetchall():
            if name != index:
                db.execute("delete from " + sql_identifier(name))
        db.commit()
        db.execute("vacuum")


def github_payloads(cfg, keys, versions):
    from management.catalog.directory_inputs import github_location, MAX, clean

    repo, ref, prefix, headers = github_location(cfg)
    ident = (repo, ref)
    with httpx.Client(headers=headers, timeout=40, follow_redirects=False) as client:

        def check(r):
            if r.status_code in (401, 403):
                raise DomainError("GitHub 拒绝访问，请检查授权或请求限额", 403)
            if r.status_code >= 500 or r.status_code in (408, 429):
                raise SourceUnavailable("GitHub 暂时不可用")
            if r.status_code != 200:
                raise DomainError("GitHub 文件或版本不可用，请重新扫描目录", 409)

        if ident not in versions and not headers:
            # Git's public refs endpoint works independently of the REST quota.
            refs = client.get(
                "https://github.com/" + repo + ".git/info/refs?service=git-upload-pack"
            )
            if refs.status_code == 200:
                advertised = {
                    name: sha
                    for sha, name in re.findall(
                        r"[0-9a-f]{4}([0-9a-f]{40}) ([^\x00\n ]+)", refs.text
                    )
                }
                for name in (
                    ["HEAD"]
                    if ref == "HEAD"
                    else [
                        "refs/heads/" + ref,
                        "refs/tags/" + ref + "^{}",
                        "refs/tags/" + ref,
                    ]
                ):
                    if name in advertised:
                        versions[ident] = advertised[name]
                        break
        if ident not in versions:
            r = client.get(
                "https://api.github.com/repos/"
                + repo
                + "/commits/"
                + quote(ref, safe="")
            )
            check(r)
            sha = r.json().get("sha", "")
            if not re.fullmatch("[a-f0-9]{40}", sha):
                raise DomainError("无法确认 GitHub 版本", 409)
            versions[ident] = sha
        for key in sorted(keys):
            url = (
                "https://raw.githubusercontent.com/"
                + repo
                + "/"
                + versions[ident]
                + "/"
                + quote(prefix + clean(key), safe="/")
            )
            with client.stream("GET", url) as r:
                check(r)
                data = bytearray()
                for chunk in r.iter_bytes():
                    data.extend(chunk)
                    if len(data) > MAX:
                        raise DomainError("所选文件超过读取上限")
                yield key, bytes(data)


def directory(c, reg, tables, out, versions):
    from management.catalog import directory_jobs as jobs
    from management.catalog.directory_inputs import entries
    from management.catalog.directory_index import build, digest

    sid = reg["id"]
    d = jobs.home(c, sid)
    cfg = jobs.read(d / "config")
    previous = c.sources.resolve_path(reg["path"])
    index = "dir_" + digest(sid.encode())[:10] + "_files"
    wanted = set(tables) - {index}
    if not wanted:
        return previous
    with closing(SQLiteSource(previous).connection()) as db:
        keys = {
            file
            for file, aliases in db.execute(
                "select file,tables_json from " + index + " where state='表格'"
            )
            if wanted.intersection(json.loads(aliases))
        }
    if not keys:
        raise DomainError("没有找到对应的来源文件，请重新扫描", 409)
    outer = {k.split("!/", 1)[0] for k in keys}
    if cfg["kind"] == "github":
        cfg = dict(cfg, _payloads=github_payloads(cfg, outer, versions))
    else:
        cfg = dict(cfg, _keys=outer)

    def selected():
        missing = set(keys)
        for k, data in entries(c, cfg, d):
            if k in missing:
                missing.remove(k)
                yield k, data
        if missing:
            raise DomainError("查询所需文件已移除，请重新扫描", 409)

    snapshot, summary = build(
        out, sid, selected(), previous, merge=cfg["merge"], force=True
    )
    if summary["errors"] or not wanted <= snapshot["tables"].keys():
        raise DomainError("所需文件结构变化或解析失败，请重新扫描", 409)
    if index in tables:
        with closing(sqlite3.connect(out)) as db:
            db.execute("attach database ? as old", (str(previous),))
            db.execute("delete from main." + index)
            db.execute("insert into main." + index + " select * from old." + index)
            db.commit()
    return out


def physical(c, reg, tables):
    from management.catalog.connectors.service import asset_alias

    sid = reg["id"]
    if reg.get("server_path"):
        from external_sources import MAX_BYTES
        from management.catalog.source_uploads import _parse_tables

        try:
            path = c.sources.resolve_path(reg["server_path"])
            with path.open("rb") as src:
                payload = src.read(MAX_BYTES + 1)
        except (OSError, ValueError) as exc:
            raise DomainError("服务器文件不可读，请检查路径和权限", 409) from exc
        available, _ = _parse_tables(path.name, payload)
        return {
            alias: available[key]
            for alias, key in reg["server_tables"].items()
            if alias in tables and key in available
        }
    endpoint, cfg = c.connected.credentials(sid)
    assets = [a for a in reg["selected_assets"] if asset_alias(sid, a) in tables]
    prior = c.store.require("scan", sid)["tables"]
    columns = next(iter(prior.values()), {}).get("column_details", ())
    _, rows = c.connected.load(endpoint, cfg, assets, columns)
    return {asset_alias(sid, a): rows[a] for a in assets if a in rows}


def materialize(c, reg, tables, root, versions):
    from management.catalog.source_uploads import _make_snapshot

    sid = reg["id"]
    if c.source_removed(sid) or c.hidden_tables(sid).intersection(tables):
        raise DomainError("来源或表已移除", 403)
    out = root / (uuid.uuid4().hex + ".sqlite")
    try:
        if reg.get("origin"):
            from management.catalog.source_uploads import refresh_public_query

            reg = refresh_public_query(c, reg, live_path=out)
        elif reg.get("directory_job"):
            out = directory(c, reg, tables, out, versions)
        else:
            data = physical(c, reg, tables)
            if set(data) != set(tables):
                raise DomainError("所需来源表已变化，请重新扫描", 409)
            _make_snapshot(out, data)
    except (httpx.TransportError, TimeoutError, ConnectionError) as exc:
        raise SourceUnavailable("源端连接中断，请稍后重试", sid) from exc
    expected = c.store.require("scan", sid)["tables"]
    actual = SQLiteSource(out, selected_tables=tables).snapshot()["tables"]
    for name in tables:
        if (
            name not in expected
            or name not in actual
            or expected[name]["columns"] != actual[name]["columns"]
        ):
            raise DomainError("来源字段发生变化，请重新扫描并确认", 409)
    if c.store.require("source", sid)["version"] != reg["version"] or c.source_removed(
        sid
    ):
        raise DomainError("读取期间来源版本变化，请重试", 409)
    return out


def query_path(c, reg, tables):
    scope = _scope.get()
    if not scope:
        raise DomainError("实时读取需要查询任务上下文")
    root, cache = scope
    key = (reg["id"], reg["version"], tuple(sorted(tables)))
    if key not in cache:
        cache[key] = materialize(c, reg, tables, root, cache)
    return cache[key]
