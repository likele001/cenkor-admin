"""排期日历聚合。

日历回答的是「什么时候发什么」，和效果统计（发了之后表现如何）是两类问题：
这里只读现有条目 + 发布任务，不改任何写入逻辑 —— 改期仍在条目编辑页做，
日历只是把已有的 ``scheduled_at`` / ``published_at`` 摊到时间轴上。

归类口径：
- 有 ``scheduled_at`` → 排期（未来定时），按它的业务自然日归格；
- 没有排期但有 ``published_at`` → 已发布，按发布日归格；
- 两个都没有 → 未排期草稿，单独成桶，提醒安排。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms.tracking import biz_date_of, biz_today


def _month_bounds(month: str | None) -> tuple[date, date]:
    """解析月份参数，返回该月第一天与最后一天。空 = 本月。"""
    today = biz_today()
    if not month:
        first = today.replace(day=1)
    else:
        y, m = month.split("-")
        first = date(int(y), int(m), 1)
    if first.month == 12:
        nxt = date(first.year + 1, 1, 1)
    else:
        nxt = date(first.year, first.month + 1, 1)
    return first, nxt - timedelta(days=1)


def _iso(ts: datetime | None) -> str | None:
    return ts.isoformat() if ts else None


async def calendar_overview(
    db: AsyncSession,
    *,
    site_id: int,
    month: str | None = None,
) -> dict[str, Any]:
    first, last = _month_bounds(month)
    today = biz_today()
    horizon = last + timedelta(days=30)  # 月底也能看到下一周的排期
    next_month = last + timedelta(days=1)

    # 当月内发布的内容 + 当月及未来 30 天内排期的内容。
    # 历史已发布条目不在本月格内出现 —— 翻到哪个月就看哪个月。
    rows = await db.execute(
        text(
            """
            SELECT e.id, e.title, e.slug, e.status, e.scheduled_at, e.published_at,
                   e.ai_origin, c.name AS category_name
            FROM cms_entries e
            LEFT JOIN cms_categories c ON c.id = e.category_id
            WHERE e.site_id = :sid AND e.deleted_at IS NULL
              AND (
                    (e.scheduled_at IS NOT NULL
                       AND e.scheduled_at >= :first AND e.scheduled_at < :horizon)
                 OR (e.published_at IS NOT NULL
                       AND e.published_at >= :first AND e.published_at < :next_month)
              )
            ORDER BY COALESCE(e.scheduled_at, e.published_at) ASC
            """
        ),
        {
            "sid": site_id,
            "first": datetime.combine(first, datetime.min.time()),
            "horizon": datetime.combine(horizon, datetime.min.time()),
            "next_month": datetime.combine(next_month, datetime.min.time()),
        },
    )

    entries = [
        {
            "entry_id": int(r.id),
            "title": r.title or "",
            "slug": r.slug or "",
            "status": r.status,
            "scheduled_at": _iso(r.scheduled_at),
            "published_at": _iso(r.published_at),
            "category_name": r.category_name or "",
            "ai_origin": r.ai_origin,
            "_day": biz_date_of(r.scheduled_at or r.published_at),
            "_kind": "scheduled" if r.scheduled_at else "published",
        }
        for r in rows.mappings()
    ]

    # 未排期草稿：两个时间字段都为空，按最近更新倒序，限 50 条避免拖垮页面。
    draft_rows = await db.execute(
        text(
            """
            SELECT e.id, e.title, e.slug, e.status, e.ai_origin,
                   c.name AS category_name
            FROM cms_entries e
            LEFT JOIN cms_categories c ON c.id = e.category_id
            WHERE e.site_id = :sid AND e.deleted_at IS NULL
              AND e.scheduled_at IS NULL AND e.published_at IS NULL
            ORDER BY e.updated_at DESC NULLS LAST
            LIMIT 50
            """
        ),
        {"sid": site_id},
    )
    for r in draft_rows.mappings():
        entries.append(
            {
                "entry_id": int(r.id),
                "title": r.title or "",
                "slug": r.slug or "",
                "status": r.status,
                "scheduled_at": None,
                "published_at": None,
                "category_name": r.category_name or "",
                "ai_origin": r.ai_origin,
                "_day": None,
                "_kind": "draft",
            }
        )

    # 已成功分发的渠道标签，按条目归并去重。
    entry_ids = [e["entry_id"] for e in entries]
    channels_by_entry: dict[int, list[str]] = {}
    if entry_ids:
        job_rows = await db.execute(
            text(
                """
                SELECT j.entry_id, c.channel_key, c.name
                FROM cms_publish_jobs j
                JOIN cms_publish_channels c ON c.id = j.channel_id
                WHERE j.status = 'success' AND j.entry_id = ANY(:ids)
                """
            ),
            {"ids": entry_ids},
        )
        for jr in job_rows.mappings():
            channels_by_entry.setdefault(int(jr.entry_id), [])
            if jr.channel_key not in channels_by_entry[int(jr.entry_id)]:
                channels_by_entry[int(jr.entry_id)].append(jr.channel_key)

    days: dict[str, list[dict[str, Any]]] = {}
    unscheduled: list[dict[str, Any]] = []
    summary = {"scheduled": 0, "published": 0, "unscheduled": 0}

    for e in entries:
        kind = e["_kind"]
        item = {
            "entry_id": e["entry_id"],
            "title": e["title"],
            "slug": e["slug"],
            "status": e["status"],
            "kind": kind,
            "scheduled_at": e["scheduled_at"],
            "published_at": e["published_at"],
            "category_name": e["category_name"],
            "ai_origin": e["ai_origin"],
            "channels": channels_by_entry.get(e["entry_id"], []),
        }
        if e["_day"] is None:
            unscheduled.append(item)
            summary["unscheduled"] += 1
        else:
            days.setdefault(e["_day"].isoformat(), []).append(item)
            summary[kind] += 1

    return {
        "month": first.strftime("%Y-%m"),
        "today": today.isoformat(),
        "first": first.isoformat(),
        "last": last.isoformat(),
        "days": days,
        "unscheduled": unscheduled,
        "summary": summary,
    }
