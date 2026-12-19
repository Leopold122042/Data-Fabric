"""Apply reviewed metadata to the same published GitHub directory, without copying data."""

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from management.catalog.service import Catalog
from management.catalog.join_review import JoinReview
from management.catalog.field_library import FieldLibrary
from platform_core.storage import Store


def fingerprint(file, table):
    h = hashlib.sha256()
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for row in db.execute(
            'SELECT file,sha256 FROM "' + table.replace('"', '""') + '" ORDER BY file'
        ):
            h.update(json.dumps(row).encode() + b"\n")
    return h.hexdigest()


def restore(c, sid, root, apply):
    config = json.loads(
        Path(__file__).with_name("catalog.json").read_text(encoding="utf-8")
    )
    actor = "catalog-restore"
    lib = FieldLibrary(c.store)
    joins = JoinReview(SimpleNamespace(management=SimpleNamespace(catalog=c)))
    with c.store.atomic():
        src = c.store.require("source", sid)
        if c.source_removed(sid) or src.get("directory_job") != sid:
            raise ValueError("请选择已发布的目录数据源")
        scan = c.store.require("scan", sid)["tables"]
        mapping = {v["logical_label"]: k for k, v in scan.items()}
        if set(mapping) != set(config["tables"]) or len(scan) != len(mapping):
            raise ValueError("逻辑表清单不一致")
        path = (root / src["path"]).resolve()
        if (
            not path.is_relative_to(root.resolve())
            or fingerprint(path, mapping["目录文件索引"]) != config["manifest_sha256"]
        ):
            raise ValueError("目录文件版本不同，请重新核验关联")
        tables = {
            o["table"]: o
            for o in c.objects(kind="table", source_id=sid, status="active")
        }
        fields = {
            (o["table"], o["name"]): o
            for o in c.objects(kind="field", source_id=sid, status="active")
        }
        ids = {}
        for label, spec in config["tables"].items():
            key = mapping[label]
            table = tables[key]
            if apply and table["meaning"] != spec["meaning"]:
                c.annotate(
                    table["id"],
                    dict(meaning=spec["meaning"], expected_version=table["version"]),
                    actor,
                )
            for name, item in spec["fields"].items():
                obj = fields[key, name]
                if obj["structure"].get("type") != item["type"]:
                    raise ValueError(label + " " + name + " 类型不同")
                oid = obj["id"]
                ids[label, name] = oid
                old = c.store.require("field_definition", oid)
                body = item["definition"]
                if old["status"] == "confirmed" and all(
                    old.get(k) == v for k, v in body.items()
                ):
                    continue
                if old.get("manual_semantics"):
                    raise ValueError(label + " " + name + " 存在不同的人工定义")
                if apply:
                    changed = lib.save(
                        oid,
                        dict(body, expected_version=old["version"]),
                        actor,
                        manual=True,
                    )
                    lib.save(
                        oid,
                        dict(
                            expected_version=changed["version"],
                            confirmation_note=body["basis"],
                        ),
                        actor,
                        confirm=True,
                    )
        for rel in config["relations"]:
            pair = [ids[tuple(x)] for x in rel["pair"]]
            body = dict(pairs=[pair], note=rel["note"])
            body["binding"] = joins._pairs(body)[2]
            if apply:
                joins.save_manual(body, actor)
        print(
            "已恢复" if apply else "已核对",
            len(mapping),
            "张表",
            len(ids),
            "个字段",
            len(config["relations"]),
            "条关联",
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source_id")
    parser.add_argument("--control", type=Path, default=ROOT / "runtime")
    parser.add_argument("--data", type=Path, default=ROOT / "work/demo-data")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    db = args.control / "management/control.db"
    if not db.is_file():
        parser.error("找不到管理库，请指定 --control")
    cfg = json.loads(
        (args.control / "directory-jobs" / args.source_id / "config").read_text(
            encoding="utf-8"
        )
    )
    if (
        cfg["kind"] != "github"
        or cfg["path"]
        != json.loads(
            Path(__file__).with_name("catalog.json").read_text(encoding="utf-8")
        )["source"]["path"]
    ):
        parser.error("GitHub 目录不匹配")
    restore(Catalog(Store(db)), args.source_id, args.data, args.apply)
