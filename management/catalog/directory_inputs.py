"""Directory transports. Each reader yields (relative POSIX key, complete bytes)."""

import fnmatch, io, os, re, stat, tarfile, zipfile
from pathlib import Path
from urllib.parse import quote, urlsplit, unquote
import httpx
from platform_core.storage import DomainError
from management.catalog.connectors.files import s3_objects, sftp_objects

MAX = 128 * 1024**2


def clean(key):
    if (
        not isinstance(key, str)
        or len(key) > 1024
        or any(ord(c) < 32 for c in key)
        or "\\" in key
        or ":" in key
        or any(p in ("", ".", "..", ".git") for p in key.split("/"))
    ):
        raise DomainError("目录包含不安全路径，请检查相对路径")
    return key


def bounded(f):
    data = f.read(MAX + 1)
    if len(data) > MAX:
        raise DomainError("单文件超过 128 MiB，原版本未修改，请拆分或排除")
    return data


def wanted(cfg, key):
    if "_keys" in cfg and key not in cfg["_keys"]:
        return False
    if not cfg.get("recursive", True) and "/" in key:
        return False
    if any(fnmatch.fnmatchcase(key, p) for p in cfg.get("exclude", ())):
        return False
    return (
        not cfg.get("include")
        or any(fnmatch.fnmatchcase(key, p) for p in cfg["include"])
        or cfg.get("archives")
        and key.lower().endswith(
            (".zip", ".tar", ".tgz", ".tar.gz", ".tar.xz", ".tar.bz2")
        )
    )


def local(root, cfg):
    def fail(e):
        raise e

    for base, dirs, files in os.walk(root, onerror=fail):
        dirs[:] = sorted(
            d for d in dirs if d != ".git" and not (Path(base) / d).is_symlink()
        )
        if not cfg["recursive"]:
            dirs.clear()
        for name in sorted(files):
            p = Path(base) / name
            if (
                not wanted(cfg, p.relative_to(root).as_posix())
                or p.is_symlink()
                or not p.is_file()
            ):
                continue
            if not p.resolve().is_relative_to(root):
                raise DomainError("文件超出目录范围")
            before = p.stat()
            with p.open("rb") as f:
                data = bounded(f)
            if before.st_mtime_ns != p.stat().st_mtime_ns or before.st_size != len(
                data
            ):
                raise DomainError("扫描期间文件发生变化，请重新扫描")
            yield p.relative_to(root).as_posix(), data


def github_location(cfg):
    url = urlsplit(cfg["path"])
    parts = unquote(url.path.strip("/")).split("/")
    if (
        url.scheme != "https"
        or url.netloc != "github.com"
        or len(parts) < 2
        or not all(
            re.fullmatch("[A-Za-z0-9_.-]+", s) and s not in (".", "..")
            for s in parts[:2]
        )
        or len(parts) > 2
        and (parts[2] != "tree" or len(parts) < 4)
    ):
        raise DomainError(
            "请填写 GitHub 仓库首页或 tree 目录地址，单文件请选择 GitHub 文件"
        )
    repo = "/".join(parts[:2]).removesuffix(".git")
    ref = cfg.get("ref") or (parts[3] if len(parts) > 3 else "HEAD")
    prefix = "/".join(parts[4:])
    if prefix:
        prefix = clean(prefix) + "/"
    token = (
        os.getenv("MEDFABRIC_GITHUB_READ_TOKEN", "")
        if repo in os.getenv("MEDFABRIC_GITHUB_REPOS", "").split(",")
        else ""
    )
    headers = {"Authorization": "Bearer " + token} if token else {}
    return repo, ref, prefix, headers


def github(cfg):
    repo, ref, prefix, headers = github_location(cfg)
    with httpx.stream(
        "GET",
        "https://codeload.github.com/"
        + repo
        + "/tar.gz/"
        + quote(clean(ref), safe="/"),
        headers=headers,
        timeout=90,
    ) as response:
        if response.status_code != 200:
            raise DomainError(
                f"GitHub 返回 HTTP {response.status_code}，请检查仓库、版本及读取权限"
            )
        import tempfile

        with tempfile.TemporaryFile() as f:
            for chunk in response.iter_bytes():
                f.write(chunk)
                if f.tell() > 2**30:
                    raise DomainError("仓库压缩包超过 1 GiB")
            f.seek(0)
            yield from tar_entries(f, prefix, cfg)


def tar_entries(f, prefix=None, cfg=None):
    total = 0
    with tarfile.open(fileobj=f, mode="r|*") as archive:
        for m in archive:
            total += m.size
            if total > 4 * 1024**3:
                raise DomainError("归档解压体积超过限制")
            if not m.isfile():
                continue
            key = m.name
            if prefix is not None:
                key = key.partition("/")[2]
                if not key.startswith(prefix):
                    continue
                key = key[len(prefix) :]
            if cfg and not wanted(cfg, key):
                continue
            yield clean(key), bounded(archive.extractfile(m))


def raw(catalog, cfg, home):
    kind = cfg["kind"]
    if kind == "upload":
        yield from local(home / "input", cfg)
    elif kind == "server":
        root = catalog.sources.root
        p = root / clean(cfg["path"])
        if (
            p.resolve() != p
            or not p.is_dir()
            or home.parent.is_relative_to(p)
            or p.is_relative_to(home.parent)
            or p.is_relative_to(catalog.connected.private)
            or catalog.connected.private.is_relative_to(p)
            or not p.is_relative_to(root)
            or p.parts[len(root.parts)]
            in ("directory-versions", "source-uploads", "connector-credentials")
        ):
            raise DomainError(
                "请选择数据根目录内的有效子目录，不能使用符号链接或内部版本目录"
            )
        yield from local(p, cfg)
    elif kind == "github":
        yield from cfg.get("_payloads", github(cfg))
    elif kind == "cloud":
        from external_sources import list_directory, fetch, box_url

        auth = (cfg["username"], cfg["secret"])
        todo = [(cfg["path"], "")]
        while todo:
            folder, base = todo.pop()
            page = list_directory(folder, *auth)
            if len(page["items"]) >= page["limit"]:
                raise DomainError("云盘目录达到列举上限，无法确认完整性")
            for item in page["items"]:
                key = clean(base + item["name"])
                if item["directory"]:
                    if cfg["recursive"]:
                        todo.append((item["path"], key + "/"))
                elif wanted(cfg, key):
                    yield key, fetch(box_url(item["path"]), "GET", *auth)
    else:
        endpoint, config = catalog.connected.config(cfg)
        if endpoint["kind"] not in ("s3", "sftp"):
            raise DomainError("需要 S3 或 SFTP 端点")
        with (s3_objects if endpoint["kind"] == "s3" else sftp_objects)(
            endpoint, config
        ) as (objects, read):
            for key, size, version in objects:
                if not wanted(cfg, key):
                    continue
                data = read(clean(key), version)
                if len(data) != size:
                    raise DomainError("远端文件未完整读取，请检查大小或版本")
                yield key, data


def entries(catalog, cfg, home):
    budget = 0

    def unpack(key, data, depth=0):
        nonlocal budget
        budget += len(data)
        if budget > 4 * 1024**3:
            raise DomainError("累计读取量超过 4 GiB，请按目录拆分")
        clean(key)
        if not cfg["recursive"] and "/" in key:
            return
        if any(fnmatch.fnmatchcase(key, pat) for pat in cfg["exclude"]):
            return
        if not cfg["include"] or any(
            fnmatch.fnmatchcase(key, pat) for pat in cfg["include"]
        ):
            yield key, data
        if depth >= 2 or not cfg["archives"]:
            return
        if key.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for m in z.infolist():
                    if m.is_dir() or stat.S_ISLNK(m.external_attr >> 16):
                        continue
                    with z.open(m) as f:
                        yield from unpack(
                            key + "!/" + clean(m.filename), bounded(f), depth + 1
                        )
        elif key.lower().endswith((".tar", ".tgz", ".tar.gz", ".tar.xz", ".tar.bz2")):
            for name, body in tar_entries(io.BytesIO(data)):
                yield from unpack(key + "!/" + name, body, depth + 1)

    for key, data in raw(catalog, cfg, home):
        yield from unpack(key, data)
