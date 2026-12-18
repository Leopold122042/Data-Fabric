"""Private workflow results live on the execution side, separate from history."""

import io
import hmac
import os
import json
import time
from platform_core.storage import DomainError, now


def cipher(rt, owner, jid, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    domain = b"medfabric/protected-flow/v1"
    secret = hmac.digest(rt.execution.delivery.key, domain, "sha256")
    aad = json.dumps([rt.execution.store.environment, owner, jid, key]).encode()
    return AESGCM(secret), aad


def init(con):
    con.execute(
        """CREATE TABLE IF NOT EXISTS saved_query_outputs(
        environment TEXT, owner TEXT, workflow TEXT, step TEXT, saved_at TEXT, data BLOB NOT NULL,
        PRIMARY KEY(environment,owner,workflow,step))"""
    )

    con.execute(
        """CREATE TABLE IF NOT EXISTS protected_expiry(
        environment TEXT,owner TEXT,workflow TEXT,expires TEXT,PRIMARY KEY(environment,owner,workflow))"""
    )
    con.execute(
        """DELETE FROM saved_query_outputs WHERE (environment,owner,workflow) IN
                (SELECT environment,owner,workflow FROM protected_expiry WHERE expires<=?)""",
        (now(),),
    )
    con.execute("DELETE FROM protected_expiry WHERE expires<=?", (now(),))


def entries(store, owner, jid=None):
    with store.connection() as con:
        init(con)
        sql = "SELECT workflow,MAX(saved_at),COUNT(*) FROM saved_query_outputs WHERE environment=? AND owner=?"
        args = [store.environment, owner]
        if jid:
            sql += " AND workflow=?"
            args.append(jid)
        return {
            k: dict(saved_at=t, outputs=n)
            for k, t, n in con.execute(
                sql + " GROUP BY workflow ORDER BY MAX(saved_at) DESC", args
            )
        }


def persist(rt, user, job, cache, checked):
    partial = job["status"] == "partial" and any(
        b.get("protected") for b in job["bindings"].values()
    )
    if job["status"] != "done" and not partial:
        raise DomainError("请完成全部步骤后再保存整套结果")
    store = rt.execution.store
    owner, jid = user["id"], job["id"]
    if entries(store, owner, jid):
        return {"saved": True}
    stamp, frames = cache.get(jid, (0, {}))
    steps = [
        s["id"]
        for s in job["steps"]
        if s["deliver"]
        and (
            not partial
            or (
                job["bindings"][s["id"]].get("protected")
                and job["records"].get(s["id"], {}).get("status") == "done"
            )
        )
    ]
    if not steps or time.time() - stamp > 3600 or any(k not in frames for k in steps):
        raise DomainError("完整结果已释放，请重新执行后保存。")
    for k in steps:
        binding = checked(rt, user, job, k)
        if not binding["visible"] and not binding.get("protected"):
            raise DomainError("部分成果尚无查看权限，未保存任何结果。", 403)
    with store.connection() as con:
        init(con)
        saved = now()
        if any(job["bindings"][k].get("protected") for k in steps):
            from datetime import datetime, timedelta

            expires = (
                datetime.fromisoformat(job["updated_at"]) + timedelta(days=7)
            ).isoformat()
            if expires <= saved:
                raise DomainError("结果已过期，请重新执行")
            con.execute(
                "INSERT OR IGNORE INTO protected_expiry VALUES(?,?,?,?)",
                (store.environment, owner, jid, expires),
            )
        for k in steps:
            try:
                data = frames[k].to_parquet(
                    index=False, engine="pyarrow", compression="zstd"
                )
                if job["bindings"][k].get("protected"):
                    box, aad = cipher(rt, owner, jid, k)
                    nonce = os.urandom(12)
                    data = nonce + box.encrypt(nonce, data, aad)
            except Exception as exc:
                raise DomainError(
                    "步骤 " + k + " 的结果无法保存，整套结果均未写入。"
                ) from exc
            con.execute(
                "INSERT OR IGNORE INTO saved_query_outputs VALUES(?,?,?,?,?,?)",
                (store.environment, owner, jid, k, saved, data),
            )
    return {"saved": True, "outputs": len(steps)}


def read(store, owner, jid, key, protected_runtime=None):
    import pandas as pd

    with store.connection() as con:
        init(con)
        row = con.execute(
            "SELECT data FROM saved_query_outputs WHERE environment=? AND owner=? AND workflow=? AND step=?",
            (store.environment, owner, jid, key),
        ).fetchone()
    if row is None:
        raise DomainError("当前结果已释放，请按原方案重新执行。")
    data = row[0]
    if protected_runtime:
        from cryptography.exceptions import InvalidTag

        box, aad = cipher(protected_runtime, owner, jid, key)
        try:
            data = box.decrypt(data[:12], data[12:], aad)
        except (InvalidTag, ValueError):
            raise DomainError("结果完整性校验失败，请重新查询", 409) from None
    return pd.read_parquet(io.BytesIO(data), engine="pyarrow")


def remove(store, owner, jid):
    with store.connection() as con:
        init(con)
        con.execute(
            "DELETE FROM saved_query_outputs WHERE environment=? AND owner=? AND workflow=?",
            (store.environment, owner, jid),
        )
    return {"deleted": True}
