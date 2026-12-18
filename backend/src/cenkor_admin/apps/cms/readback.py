"""发布后回读校验（P0-4）。

把「官网渠道发布成功」这一步之后的复核收敛成一组纯函数：

- :func:`classify_entry` 把条目归入 ``deleted / expired / future / published /
  draft / 其它原始状态``，补齐 future（定时未来态）与 expired（已过期）归类。
- :func:`inspect_entry` 按前台公开详情接口的同一口径做内部一致性回读：
  前台可见状态、时效窗口、标题正文、SEO 就位、可生成前台路径。
- :func:`format_note` 把未通过项拼成可追踪的原因说明。

设计取舍：回读走**库内同口径复核**，不向本站前台发外网请求。理由是发布
时序上静态站重建 / CDN 刷新可能尚未完成，立刻打外网 URL 容易因缓存或部署
延迟误判；库内复核保证「后台数据已达到前台可见口径」，外网可达性由后续
静态站/CDN 链路兜底。检查口径与 ``public_router`` 详情查询保持一致：
``status=published AND deleted_at IS NULL``。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

# 回读结果状态
READBACK_PENDING = "pending"      # 尚未回读（任务排队/重试中）
READBACK_OK = "ok"               # 回读通过
READBACK_MISMATCH = "mismatch"   # 条目已落地但前台口径不一致（缺正文/SEO/URL…）
READBACK_FAILED = "failed"       # 条目已删除或回读异常
READBACK_SKIPPED = "skipped"     # 非本站前台渠道，不做前台回读

_READBACK_LIMIT = 1000


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def classify_entry(entry: Any, now: datetime | None = None) -> str:
    """归类条目可见状态。

    优先级：deleted → expired → future → 原始 status。
    ``future`` 表示已排期但还没到发布时间；``expired`` 表示已过有效期。
    """
    now = now or datetime.now(UTC)
    if getattr(entry, "deleted_at", None) is not None:
        return "deleted"

    expire_at = getattr(entry, "expire_at", None)
    if expire_at is not None and expire_at < now:
        return "expired"

    scheduled_at = getattr(entry, "scheduled_at", None)
    if scheduled_at is not None and scheduled_at > now:
        return "future"

    return getattr(entry, "status", None) or "draft"


def inspect_entry(entry: Any, now: datetime | None = None) -> tuple[str, list[dict[str, Any]]]:
    """按前台口径复核条目，返回 ``(readback_status, checks)``。

    每个 check 结构：``{code, label, ok, detail}``；未通过项即原因码，可在任务
    列表里追踪。
    """
    now = now or datetime.now(UTC)
    checks: list[dict[str, Any]] = []

    # 1. 前台可见状态：与 public_router 详情查询同口径（published + 未删除）
    deleted = getattr(entry, "deleted_at", None) is not None
    status_ok = getattr(entry, "status", "") == "published" and not deleted
    checks.append(
        {
            "code": "published",
            "label": "前台可见状态",
            "ok": status_ok,
            "detail": f"status={getattr(entry, 'status', None)}",
        }
    )

    # 2. 时效窗口：未过期、已到发布时间
    expire_at = getattr(entry, "expire_at", None)
    scheduled_at = getattr(entry, "scheduled_at", None)
    expired = expire_at is not None and expire_at < now
    future = scheduled_at is not None and scheduled_at > now
    time_ok = not expired and not future
    checks.append(
        {
            "code": "time_window",
            "label": "在有效期内且已到发布时间",
            "ok": time_ok,
            "detail": f"expire_at={_iso(expire_at)}, scheduled_at={_iso(scheduled_at)}",
        }
    )

    # 3. 标题与正文就位
    title = (getattr(entry, "title", None) or "").strip()
    content = getattr(entry, "content", None)
    body_ok = bool(title) and bool(content)
    checks.append(
        {
            "code": "body",
            "label": "标题与正文就位",
            "ok": body_ok,
            "detail": f"title_len={len(title)}",
        }
    )

    # 4. SEO 标题 / 描述就位（允许整站走默认 SEO，故只做有值判断，不强制必填）
    seo = getattr(entry, "seo", None) or {}
    seo_ok = isinstance(seo, dict) and bool(seo.get("title") or seo.get("description"))
    checks.append(
        {"code": "seo", "label": "SEO 标题/描述就位", "ok": seo_ok, "detail": ""}
    )

    # 5. 可生成前台路径：有 url_path 或 slug
    url_ok = bool(getattr(entry, "url_path", None) or getattr(entry, "slug", None))
    checks.append(
        {"code": "url", "label": "可生成前台路径", "ok": url_ok, "detail": ""}
    )

    if deleted:
        return READBACK_FAILED, checks

    failed = [c for c in checks if not c["ok"]]
    return (READBACK_OK if not failed else READBACK_MISMATCH), checks


def format_note(status: str, checks: Iterable[dict[str, Any]] | None = None) -> str:
    """把回读结果拼成可追踪的说明，截断到长度上限。"""
    if status == READBACK_OK:
        return "回读通过：前台可见，标题正文与 SEO 就位"
    if status == READBACK_SKIPPED:
        return "非本站前台渠道，不做前台回读"
    if status == READBACK_PENDING:
        return "回读待执行"

    checks = list(checks or [])
    bad = [f"{c['label']}({c['code']})" for c in checks if not c.get("ok")]
    if status == READBACK_FAILED:
        note = "回读失败：条目已删除或不存在"
    else:
        note = "回读未通过：" + ("、".join(bad) if bad else "存在不一致项")
    return note[:_READBACK_LIMIT]
