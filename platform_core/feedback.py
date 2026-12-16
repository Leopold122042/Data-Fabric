"""Presentation categories only. Authorization uses typed server-side decisions."""

from platform_core.resource_acl import Missing


def feedback(exc):
    text = str(exc)
    if isinstance(exc, Missing):
        kind, label = "permission", "缺少资源权限"
    elif exc.status == 401:
        kind, label = "session", "请重新登录"
    elif any(k in text for k in ("最小分组", "少于 ", "样本不足", "交付门槛", "差异过小", "分组数量")):
        kind, label = "threshold", "分组保护"
    elif any(k in text for k in ("不支持", "未实现", "没有可用的", "未接入")):
        kind, label = "unsupported", "当前功能不适用"
    elif exc.status in (502, 503, 504) or any(k in text for k in ("连接失败", "超时", "来源离线", "VPN")):
        kind, label = "connection", "连接异常"
    elif any(k in text for k in ("复核未通过", "完整率", "未通过输出", "字段定义")):
        kind, label = "validation", "结果或目录校验未通过"
    elif exc.status == 410 or any(k in text for k in ("已过期", "已失效", "已销毁")):
        kind, label = "expired", "需要重新查询"
    elif any(k in text for k in ("专项", "分级", "策略", "受控", "不能导出")):
        kind, label = "policy", "交付策略限制"
    elif exc.status == 403:
        kind, label = "permission", "访问受限"
    elif exc.status == 409:
        kind, label = "state", "当前状态不允许操作"
    else:
        kind, label = "input", "请检查输入"
    return dict(category=kind, category_label=label)
