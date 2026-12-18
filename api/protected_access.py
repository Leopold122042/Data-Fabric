"""A grant is specific to one immutable workflow output and one channel."""

from datetime import datetime, timedelta, timezone

from platform_core.access import require_action
from platform_core.resource_acl import Scope
from platform_core.storage import DomainError, new_id, now

KIND = "protected_flow_request"


def entries(store):
    for row in store.list(KIND):
        if row["expires"] <= now() and row["status"] in ("待审批", "已批准"):
            row["status"] = "已过期"
        yield row


def mine(store, job):
    return [
        r
        for r in entries(store)
        if r["job"] == job["id"] and r["owner"] == job["owner"]
    ]


def queue(store):
    return sorted(entries(store), key=lambda r: r["updated_at"], reverse=True)


def eligible(rt, user, binding, channel):
    if not binding.get("protected") or not binding["review"] or binding["visible"]:
        raise DomainError("当前数据不开放专项申请", 403)
    if channel not in ("preview", "download"):
        raise DomainError("请选择在线查看或文件下载")
    actions = {"view"}
    if channel == "download":
        if not binding["raw_export"]:
            raise DomainError("提供方禁止文件交付", 403)
        require_action(user, "delivery.download")
        actions.add("download")
    scope = Scope(rt)
    for k in binding["keys"]:
        if not actions <= scope.rights(user, k, review_actions=actions):
            raise DomainError("当前资源存在明确禁止项，请联系提供方", 403)


def request(rt, user, job, body, action, checked):
    store = rt.management.store
    if action == "grants":
        return dict(items=mine(store, job))
    key = body.get("key")
    step = next((s for s in job["steps"] if s["id"] == key and s["deliver"]), None)
    if (
        not step
        or job["records"].get(key, {}).get("status") != "done"
        or job["status"] not in ("done", "partial")
    ):
        raise DomainError("请选择已完成的交付步骤")
    channel = body.get("channel")
    binding = checked(rt, user, job, key)
    eligible(rt, user, binding, channel)
    purpose = body.get("purpose")
    if not isinstance(purpose, str) or not 1 <= len(purpose.strip()) <= 300:
        raise DomainError("请填写用途，最多 300 字")
    expires = datetime.fromisoformat(job["updated_at"]) + timedelta(days=7)
    if expires <= datetime.now(timezone.utc):
        raise DomainError("结果已过期，请重新查询")
    with store.atomic():
        for r in mine(store, job):
            if (
                r["key"] == key
                and r["channel"] == channel
                and r["status"] in ("待审批", "已批准")
            ):
                return r
        data = dict(
            job=job["id"],
            revision=job["version"],
            owner=user["id"],
            key=key,
            channel=channel,
            sources=list(binding["sources"]),
            fields=binding["fields"],
            purpose=purpose.strip(),
            operation=step["op"],
            status="待审批",
            expires=expires.isoformat(),
        )
        return store.save(KIND, new_id("SBR"), data, 0, user["id"], "沙箱专项申请")


def decide(rt, admin, body):
    from api.composer import checked

    store = rt.management.store
    status = body["decision"]
    with store.atomic():
        r = store.require(KIND, body.get("request", ""))
        if r["owner"] == admin["id"]:
            raise DomainError("需要另一位管理员审批", 403)
        if r["expires"] <= now() or status not in {
            "待审批": ("已批准", "已拒绝"),
            "已批准": ("已撤销",),
        }.get(r["status"], ()):
            raise DomainError("申请状态已变化，请刷新", 409)
        if status == "已批准":
            job = store.require("editable_workflow", r["job"])
            user = rt.account_store.account(r["owner"])
            if not user or job["version"] != r["revision"]:
                raise DomainError("账户或任务已变化", 409)
            eligible(rt, user, checked(rt, user, job, r["key"]), r["channel"])
            r["expires"] = min(
                r["expires"],
                (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat(),
            )
        return store.save(
            KIND,
            r["id"],
            dict(r, status=status),
            body.get("version"),
            admin["id"],
            "沙箱专项" + status,
        )


def authorize(rt, user, job, key, channel, binding, audit=False):
    store = rt.management.store
    eligible(rt, user, binding, channel)
    with store.atomic():
        for r in mine(store, job):
            if (
                r["key"] == key
                and r["channel"] == channel
                and r["revision"] == job["version"]
                and r["status"] == "已批准"
            ):
                if audit:
                    store.save(
                        "protected_delivery",
                        new_id("OUT"),
                        dict(request=r["id"], job=job["id"], key=key, channel=channel),
                        0,
                        user["id"],
                        "沙箱专项交付",
                    )
                return
    raise DomainError("此结果仅可继续加工，查看与下载需要分别申请。", 403)
