"""Private scan state and atomic catalog promotion."""

import json, time, threading, uuid, shutil
from platform_core.storage import DomainError
from management.catalog.directory_index import build
from management.catalog.directory_inputs import entries, clean, MAX
from management.catalog.source_uploads import SOURCE_ID
from management.catalog.sources import SourceUnavailable

lock = threading.RLock()
active = {}


def base(c):
    p = c.connected.private.parent / "directory-jobs"
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    return p


def write(p, obj):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    tmp.chmod(0o600)
    tmp.replace(p)


def read(p):
    if not p.is_file():
        raise DomainError("目录任务已不存在，请刷新页面", 404)
    return json.loads(p.read_text())


def home(c, sid):
    if not SOURCE_ID.fullmatch(sid) or not sid.startswith("folder_"):
        raise DomainError("无效的目录编号")
    return base(c) / sid


def update(d, **kw):
    with lock:
        s = read(d / "state")
        s.update(kw, updated=time.time())
        write(d / "state", s)
        return s


def create(c, b, actor):
    sid = "folder_" + uuid.uuid4().hex[:12]
    cfg = {
        k: str(b.get(k, "")).strip()
        for k in ("path", "name", "kind", "username", "endpoint", "database", "ref")
    }
    cfg.update(
        keep_snapshot=b.get("keep_snapshot") is True,
        secret=str(b.get("secret", "")),
        scope=cfg["path"],
        recursive=b.get("recursive", True) is True,
        archives=b.get("archives") is True,
        merge=b.get("merge") is True,
    )
    for k in ("include", "exclude"):
        cfg[k] = [v.strip() for v in str(b.get(k, "")).split(",") if v.strip()]
    if not 0 < len(cfg["name"]) <= 100 or cfg["kind"] not in (
        "upload",
        "server",
        "github",
        "cloud",
        "remote",
    ):
        raise DomainError("请填写目录名称并选择来源")
    minutes = b.get("minutes", 0)
    if type(minutes) != int or minutes not in (0, 15, 60, 360, 1440):
        raise DomainError("请选择扫描周期")
    cfg["minutes"] = minutes if cfg["kind"] != "upload" else 0
    if cfg["kind"] == "remote":
        endpoint, config = c.connected.config(cfg)
        cfg["endpoint_identity"] = config["endpoint_identity"]
    d = home(c, sid)
    with lock:
        for f in base(c).glob("*/config"):
            old = read(f)
            if (
                cfg["kind"] != "upload"
                and not c.source_removed(f.parent.name)
                and all(
                    old.get(k) == cfg[k]
                    for k in (
                        "path",
                        "kind",
                        "endpoint",
                        "database",
                        "include",
                        "exclude",
                        "ref",
                        "recursive",
                    )
                )
            ):
                raise DomainError(
                    "该目录已有任务，请在目录任务中重新扫描或取消未发布的任务"
                )
        d.mkdir(mode=0o700)
        (d / "input").mkdir()
        write(d / "config", cfg)
        s = dict(
            id=sid,
            name=cfg["name"],
            phase="待上传" if cfg["kind"] == "upload" else "待扫描",
            updated=time.time(),
            uploaded=0,
            actor=actor,
            minutes=cfg["minutes"],
        )
        write(d / "state", s)
    return s


def upload(c, sid, meta, data):
    d = home(c, sid)
    with lock:
        s = read(d / "state")
        if (
            s["phase"] != "待上传"
            or len(data) > MAX
            or not isinstance(meta, list)
            or len(meta) > 250
        ):
            raise DomainError("请检查上传批次或任务状态")
        if (
            s["uploaded"] + len(meta) > 100000
            or s.get("upload_bytes", 0) + len(data) > 4 * 1024**3
        ):
            raise DomainError("上传总量超过限制")
        if sum(row[1] for row in meta) != len(data):
            raise DomainError("上传批次不完整")
        offset = 0
        created = []
        try:
            for key, size in meta:
                if type(size) != int or size < 0:
                    raise DomainError("文件长度无效")
                p = d / "input" / clean(key)
                p.parent.mkdir(exist_ok=True, parents=True)
                with p.open("xb") as f:
                    created.append(p)
                    f.write(data[offset : offset + size])
                offset += size
            return update(
                d,
                uploaded=s["uploaded"] + len(meta),
                upload_bytes=s.get("upload_bytes", 0) + len(data),
            )
        except Exception as exc:
            for p in created:
                p.unlink(missing_ok=True)
            if isinstance(exc, OSError):
                raise DomainError(
                    "无法写入上传文件，请检查重复路径、磁盘空间或权限"
                ) from None
            raise


def publish(c, sid, actor):
    d = home(c, sid)
    with lock:
        s = read(d / "state")
        if s["phase"] != "待发布":
            raise DomainError("请先完成扫描")
        snap = read(d / "snapshot")
        path = c.sources.root / "directory-versions"
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.is_symlink():
            raise DomainError("版本目录不可用")
        target = path / (uuid.uuid4().hex + ".sqlite")
        shutil.copyfile(d / "next.sqlite", target)
        target.chmod(0o600)
        keep = read(d / "config").get("keep_snapshot", False)
        if not keep:
            from management.catalog.live_read import metadata_only
            from management.catalog.directory_index import digest

            metadata_only(target, "dir_" + digest(sid.encode())[:10] + "_files")
        try:
            with c.store.atomic():
                old = c.store.get("source", sid) or {}
                if (
                    c.source_removed(sid)
                    or old
                    and not old.get("directory_job")
                    or old.get("version", 0) != s["expected"]
                ):
                    raise DomainError("来源已变化，请重新扫描")
                source = {
                    **old,
                    "source_id": sid,
                    "connector": "sqlite",
                    "name": s["name"],
                    "path": target.relative_to(c.sources.root).as_posix(),
                    "directory_job": sid,
                    "keep_snapshot": keep,
                    "read_mode": "live",
                    "directory_revision": s["revision"],
                }
                c.store.save(
                    "source", sid, source, s["expected"], actor, "发布目录扫描版本"
                )
                c.ingest(sid, snap)
                c.record_scan(
                    sid,
                    {"status": "success", "tables": snap["tables"]},
                    revision=s["revision"],
                )
        except Exception:
            target.unlink(missing_ok=True)
            raise
        (d / "next.sqlite").unlink(missing_ok=True)
        return update(d, phase="已发布", published=True)


def run(c, sid, actor):
    d = home(c, sid)
    try:
        cfg = read(d / "config")
        old = c.store.get("source", sid) or {}
        prior = c.sources.root / old["path"] if old else None
        target = d / "next.sqlite"
        target.unlink(missing_ok=True)

        def check(**kw):
            while True:
                phase = read(d / "state")["phase"]
                if phase == "已取消":
                    raise InterruptedError()
                if phase != "已暂停":
                    break
                time.sleep(0.3)
            update(d, **kw)

        snap, summary = build(
            target,
            sid,
            entries(c, cfg, d),
            prior,
            check,
            cfg["merge"],
            force=not old.get("keep_snapshot"),
        )
        if not cfg.get("keep_snapshot"):
            from management.catalog.live_read import metadata_only
            from management.catalog.directory_index import digest

            metadata_only(target, "dir_" + digest(sid.encode())[:10] + "_files")
        check(current="")
        write(d / "snapshot", snap)
        with lock:
            if read(d / "state")["phase"] == "已取消":
                return
            unchanged = (
                old.get("directory_revision") == summary["revision"]
                and not summary["changed"]
            )
            update(
                d,
                phase="已发布" if unchanged else "待发布",
                expected=old.get("version", 0),
                **summary
            )
            if unchanged:
                target.unlink()
            elif old and not summary["removed"] and not summary["errors"]:
                from management.catalog.source_changes import breaking, diff_tables

                before = (c.store.get("scan", sid) or {}).get("tables", {})
                if not breaking(diff_tables(before, snap["tables"])):
                    publish(c, sid, actor)
    except InterruptedError:
        (d / "next.sqlite").unlink(missing_ok=True)
    except Exception as exc:
        msg = (
            str(exc)
            if isinstance(exc, DomainError)
            else "目录读取失败，请检查连接、文件完整性和权限（"
            + type(exc).__name__
            + "）"
        )
        update(d, phase="失败", message=msg)
    finally:
        with lock:
            if read(d / "state")["phase"] in ("已取消", "失败"):
                (d / "next.sqlite").unlink(missing_ok=True)
            active.pop(d, None)


def action(c, sid, op, actor, wait=False):
    d = home(c, sid)
    with lock:
        if not (d / "state").is_file() or c.source_removed(sid):
            raise DomainError("目录任务不存在", 404)
        s = read(d / "state")
        if op == "publish":
            return publish(c, sid, actor)
        if op == "cancel":
            if s["phase"] == "已发布":
                raise DomainError("已发布来源请使用移除数据源")
            s = update(d, phase="已取消")
            if d not in active and s.get("published"):
                (d / "next.sqlite").unlink(missing_ok=True)
                return update(
                    d,
                    phase="已发布",
                    message="已取消更新，保留原版本",
                    tables=[],
                    issues=[],
                )
            if d not in active and not s.get("published"):
                shutil.rmtree(d)
            return s
        if op in ("pause", "resume") and d in active:
            if s["phase"] not in ("扫描中", "已暂停"):
                raise DomainError("扫描已结束")
            return update(d, phase="已暂停" if op == "pause" else "扫描中")
        if s["phase"] == "待上传":
            raise DomainError("请先上传完整目录")
        if op not in ("scan", "resume") or d in active or len(active) >= 4:
            raise DomainError("请等待当前扫描结束")
        s = update(
            d,
            phase="扫描中",
            message="",
            current="",
            files=0,
            issues=[],
            tables=[],
            errors=0,
        )
        t = threading.Thread(target=run, args=(c, sid, actor), daemon=True)
        active[d] = t
        t.start()
    if wait:
        t.join()
    return read(d / "state")


def jobs(c):
    with lock:
        out = []
        for f in base(c).glob("*/state"):
            s = read(f)
            if c.source_removed(s["id"]):
                continue
            if s["phase"] in ("扫描中", "已暂停") and f.parent not in active:
                s["phase"] = "已中断"
            out.append(s)
        return sorted(out, key=lambda s: -s["updated"])


def due(c):
    for s in jobs(c):
        if (
            s.get("published")
            and s["phase"] in ("已发布", "失败")
            and s["minutes"]
            and time.time() - s["updated"] >= 60 * s["minutes"]
        ):
            try:
                action(c, s["id"], "scan", "system")
            except DomainError:
                continue


def fresh(c, reg):
    sid = reg["id"]
    d = home(c, sid)
    if read(d / "config")["kind"] == "upload":
        return reg
    with lock:
        if d in active or read(d / "state")["phase"] == "待发布":
            raise SourceUnavailable("目录正在扫描或等待复核", sid)
    s = action(c, sid, "scan", "system", True)
    if s["phase"] != "已发布":
        raise SourceUnavailable("目录更新未通过，保留上次完整版本", sid)
    return c.store.require("source", sid)


def complete_upload(c, sid, n):
    d = home(c, sid)
    with lock:
        s = read(d / "state")
        if s["phase"] != "待上传" or n != s["uploaded"] or not n:
            raise DomainError("文件尚未上传完整")
        update(d, phase="待扫描")


def manifest(c, sid, offset, issues):
    from management.catalog.sources import SQLiteSource
    from management.catalog.directory_index import digest
    from contextlib import closing

    with lock:
        d = home(c, sid)
        if not (d / "state").is_file() or c.source_removed(sid):
            raise DomainError("任务不存在", 404)
        s = read(d / "state")
        if s["phase"] == "待发布":
            path = d / "next.sqlite"
        elif s["phase"] == "已发布":
            path = c.sources.resolve_path(c.store.require("source", sid)["path"])
        else:
            raise DomainError("扫描尚未完成")
        table = "dir_" + digest(sid.encode())[:10] + "_files"
        where = " where state in ('解析失败','LFS 指针','空文件')" if issues else ""
        with closing(SQLiteSource(path).connection()) as db:
            rows = db.execute(
                "select file,bytes,state from "
                + table
                + where
                + " order by file limit 101 offset ?",
                (offset,),
            ).fetchall()
        return dict(items=rows[:100], more=len(rows) > 100)


def recognition_inputs(c, sid, revision):
    """Internal worker hook. Never expose source bytes through catalog or status APIs."""
    from management.catalog.directory_index import digest
    from management.catalog.sources import SQLiteSource
    from contextlib import closing

    reg = c.store.require("source", sid)
    if (
        not reg.get("directory_job")
        or c.source_removed(sid)
        or revision != reg["directory_revision"]
    ):
        raise DomainError("目录版本已变更", 409)
    table = "dir_" + digest(sid.encode())[:10] + "_files"
    d = home(c, sid)
    with closing(SQLiteSource(c.sources.resolve_path(reg["path"])).connection()) as db:
        pending = {
            k: (h, rid)
            for k, h, rid in db.execute(
                "select file,sha256,resource_id from " + table + " where state='待识别'"
            )
        }
    if not pending:
        return
    for key, data in entries(c, read(d / "config"), d):
        if key not in pending:
            continue
        h, rid = pending.pop(key)
        if digest(data) != h:
            raise DomainError("文件已更新，请重新扫描", 409)
        yield dict(file=key, sha256=h, resource_id=rid, revision=revision), data
    if pending:
        raise DomainError("文件已移除，请重新扫描", 409)
