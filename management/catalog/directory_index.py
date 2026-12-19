"""Build an isolated generation from complete input files."""

import csv, io, hashlib, json, re, sqlite3, zipfile
from pathlib import Path
from contextlib import closing
from management.catalog.source_uploads import _column_type, _parsed_tables
from management.catalog.sources import SQLiteSource
from platform_core.storage import DomainError


def digest(data):
    return hashlib.sha256(data).hexdigest()


def quote(s):
    return '"' + s.replace('"', '""') + '"'


def structured(path, data):
    ext = path.suffix.lower()
    if ext in (".sqlite", ".db", ".sqlite3"):
        with closing(sqlite3.connect(":memory:")) as src:
            src.deserialize(data)
            src.execute("pragma trusted_schema=OFF")
            src.execute("pragma query_only=ON")
            for schema, name, kind, *_ in src.execute("pragma table_list"):
                if schema != "main" or kind != "table" or name.startswith("sqlite_"):
                    continue
                cols = list(src.execute("pragma table_info(" + quote(name) + ")"))
                types = [
                    (
                        t.upper()
                        if t.upper() in ("INTEGER", "REAL", "TEXT", "BLOB", "NUMERIC")
                        else "TEXT"
                    )
                    for _, _, t, *_ in cols
                ]
                yield name, [c[1] for c in cols], types, src.execute(
                    "select * from " + quote(name)
                )
        return
    if ext in (".csv", ".tsv"):
        reader = csv.reader(
            io.StringIO(data.decode("utf-8-sig"), newline=""),
            delimiter="," if ext == ".csv" else "\t",
            strict=True,
        )
        columns = next(reader)
        rows = [r for r in reader if r]
        if any(len(r) != len(columns) for r in rows):
            raise ValueError()
        yield path.stem, columns, [
            _column_type(c, rows, i) for i, c in enumerate(columns)
        ], rows
        return
    if ext in (".arrow", ".feather", ".orc", ".parquet"):
        import pyarrow as pa
        import pyarrow.feather, pyarrow.orc, pyarrow.parquet

        table = (
            {".orc": pa.orc, ".parquet": pa.parquet}
            .get(ext, pa.feather)
            .read_table(io.BytesIO(data))
        )
        yield path.stem, table.column_names, [
            (
                "INTEGER"
                if pa.types.is_integer(t)
                else "REAL" if pa.types.is_floating(t) else "TEXT"
            )
            for t in table.schema.types
        ], (
            [
                v if isinstance(v, (str, int, float, bytes, type(None))) else str(v)
                for v in row.values()
            ]
            for row in table.to_pylist()
        )
        return
    for label, columns, types, rows in _parsed_tables(path.name, data).values():
        yield label, columns, types, rows


def status(path, data):
    ext = path.suffix.lower()
    if (
        path.name.startswith("._")
        or path.name == ".DS_Store"
        or "__MACOSX" in path.parts
    ):
        return "系统文件"
    if not data:
        return "空文件"
    if data.startswith(b"version https://git-lfs.github.com/spec/"):
        return "LFS 指针"
    if ext in (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif"):
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        return "待识别"
    if ext == ".pdf":
        if b"%PDF-" not in data[:1024] or b"%%EOF" not in data[-2048:]:
            raise ValueError()
        return "待识别"
    if ext == ".docx":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.getinfo("word/document.xml")
        return "待识别"
    if (
        ext
        in ".csv .tsv .xls .xlsx .db .sqlite .sqlite3 .json .jsonl .ndjson .xml .geojson .parquet .orc .arrow .feather".split()
    ):
        return "表格"
    if (
        ext in ".txt .md .doc .dcm .nii .wav .mp3 .mp4 .mov .avi .flac".split()
        or path.name.endswith(".nii.gz")
    ):
        return "待识别"
    return "仅索引"


def build(
    target,
    sid,
    entries,
    previous=None,
    progress=lambda **kw: None,
    merge=False,
    force=False,
):
    prefix = "dir_" + digest(sid.encode())[:10] + "_"
    index = prefix + "files"
    labels = {index: "目录文件索引"}
    old = {}
    if previous:
        with closing(SQLiteSource(previous).connection()) as src:
            old = {
                r[0]: r[1:]
                for r in src.execute(
                    "select file,sha256,state,resource_id,tables_json from " + index
                )
            }
    import uuid

    seen = set()
    total = errors = changed = 0
    hashes = {}
    groups = {}
    bindings = {}
    with closing(sqlite3.connect(target)) as db:
        db.execute(
            "create table "
            + index
            + "(file TEXT PRIMARY KEY,folder TEXT,format TEXT,bytes INTEGER,sha256 TEXT,state TEXT,resource_id TEXT,tables_json TEXT)"
        )
        if previous:
            db.execute("attach database ? as prior", (str(previous),))
        db.execute("begin")
        for i, (key, data) in enumerate(entries, 1):
            if key in seen:
                raise DomainError("目录内文件路径重复，请核对同名文件")
            seen.add(key)
            total += len(data)
            if i > 100000 or total > 4 * 1024**3:
                raise DomainError("超过单次 10 万文件或 4 GiB，请按子目录分别接入")
            path = Path(key)
            h = digest(data)
            hashes[key] = h
            prior = old.get(key)
            same = prior and prior[0] == h and prior[1] != "解析失败"
            rid = prior[2] if prior else uuid.uuid4().hex[:24]
            changed += int(not prior or prior[0] != h)
            tables = {}
            db.execute("savepoint item")
            try:
                state = prior[1] if same else status(path, data)
                if state == "表格":
                    if same and not merge and not force:
                        tables = json.loads(prior[3])
                        for alias in tables:
                            sql = db.execute(
                                "select sql from prior.sqlite_master where name=? and type='table'",
                                (alias,),
                            ).fetchone()[0]
                            db.execute(sql)
                            db.execute(
                                f"insert into main.{quote(alias)} select * from prior.{quote(alias)}"
                            )
                    else:
                        for name, cols, types, rows in structured(path, data):
                            if (
                                any(
                                    t
                                    not in (
                                        "REAL",
                                        "INTEGER",
                                        "TEXT",
                                        "BLOB",
                                        "NUMERIC",
                                    )
                                    for t in types
                                )
                                or not cols
                                or len(cols) > 512
                                or any(not c.strip() or len(c) > 200 for c in cols)
                                or len(set(c.casefold() for c in cols)) != len(cols)
                            ):
                                raise ValueError()
                            part = (
                                merge
                                and path.suffix.lower() in (".csv", ".tsv")
                                and re.fullmatch(
                                    r"(.+)[_-]part[_-]?\d+", path.stem, re.I
                                )
                            )
                            token = (
                                json.dumps([str(path.parent), part[1], cols, types])
                                if part
                                else rid + ":" + name
                            )
                            alias = prefix + digest(token.encode())[:16]
                            if part:
                                if "_source_file" in cols:
                                    raise ValueError()
                                cols = cols + ["_source_file"]
                                types = types + ["TEXT"]
                                rows = ((*r, key) for r in rows)
                            schema = ",".join(
                                quote(c) + " " + t for c, t in zip(cols, types)
                            )
                            db.execute(
                                "create table "
                                + ("if not exists " if part else "")
                                + alias
                                + "("
                                + schema
                                + ")"
                            )
                            db.executemany(
                                "insert into "
                                + alias
                                + " values ("
                                + ",".join("?" * len(cols))
                                + ")",
                                rows,
                            )
                            tables[alias] = (
                                str(path.parent / part[1])
                                if part
                                else key
                                + (
                                    " · " + name
                                    if name not in (path.stem, path.name)
                                    else ""
                                )
                            )
                    if not tables:
                        raise ValueError()
                labels.update(tables)
            except (
                ValueError,
                TypeError,
                OverflowError,
                sqlite3.DatabaseError,
                LookupError,
                OSError,
                zipfile.BadZipFile,
                RuntimeError,
                ImportError,
                StopIteration,
                csv.Error,
                EOFError,
                SyntaxError,
            ):
                db.execute("rollback to item")
                tables = {}
                state = "解析失败"
            db.execute("release item")
            for alias in tables:
                bindings.setdefault(alias, []).append((key, h))
            if state in ("解析失败", "空文件", "LFS 指针"):
                errors += 1
            db.execute(
                "insert into " + index + " values (?,?,?,?,?,?,?,?)",
                (
                    key,
                    path.parent.as_posix(),
                    path.suffix.lower(),
                    len(data),
                    h,
                    state,
                    rid,
                    json.dumps(tables, ensure_ascii=False),
                ),
            )
            if i % 100 == 0 or i == 1:
                progress(files=i, bytes=total, errors=errors, current=key)
        if not seen:
            raise DomainError("没有符合条件的文件，原版本已保留")
        removed = set(old) - seen
        for key in removed:
            groups.setdefault(old[key][0], []).append(key)
        from collections import Counter

        new_counts = Counter(hashes[k] for k in seen - old.keys())
        moved = 0
        for key in seen - old.keys():
            choices = groups.get(hashes[key], [])
            if len(choices) == 1 and new_counts[hashes[key]] == 1:
                db.execute(
                    "update " + index + " set resource_id=? where file=?",
                    (old[choices.pop()][2], key),
                )
                moved += 1
        db.commit()
        issues = db.execute(
            "select file,state from "
            + index
            + " where state in ('解析失败','空文件','LFS 指针') limit 20"
        ).fetchall()
        counts = dict(
            db.execute("select state,count(*) from " + index + " group by state")
        )
    snapshot = SQLiteSource(target).snapshot()
    for alias, info in snapshot["tables"].items():
        info["logical_label"] = labels[alias]
        if alias == index:
            continue
        info["file_revision"] = digest(json.dumps(sorted(bindings[alias])).encode())
    revision = digest(
        json.dumps([sorted(hashes.items()), counts, sorted(labels)]).encode()
    )
    snapshot["tables"][index]["file_revision"] = revision
    summary = dict(
        files=len(seen),
        bytes=total,
        errors=errors,
        issues=issues,
        counts=counts,
        changed=changed,
        removed=len(removed) - moved,
        moved=moved,
        revision=revision,
        tables=[
            dict(name=labels[k], rows=v["rows"]) for k, v in snapshot["tables"].items()
        ],
    )
    return snapshot, summary
