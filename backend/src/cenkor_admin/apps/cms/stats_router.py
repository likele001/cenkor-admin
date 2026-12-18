"""内容效果接口（看板 + 回填共用）。

挂在 ``/cms/ai/stats`` 下而不是新建 ``/cms/stats``：统计看板本来就是
AI CMS 的一部分（选题和质检都要吃这些数据），复用 ``cms:ai:read`` 权限
比新开一套权限点更省事，也不会让运营配漏权限。

接口数量刻意压到 6 个：总览接口一次返回「数字 + 趋势 + 渠道」，前端不用
并发拼四个请求，弱网下也不会出现半屏有数半屏空着。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import structlog
from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.api.deps import get_current_user
from cenkor_admin.apps.auth import models as auth_models
from cenkor_admin.apps.cms import stats as cms_stats
from cenkor_admin.apps.cms import tracking
from cenkor_admin.core.config import get_settings
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

log = structlog.get_logger()
router = APIRouter()


@router.get("/stats/overview", summary="效果总览（含趋势与渠道）")
async def stats_overview(
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    site_id = current_site_id() or 1
    return {
        "overview": await cms_stats.overview(db, site_id=site_id, days=days),
        "trend": await cms_stats.daily_trend(db, site_id=site_id, days=days),
        "channels": await cms_stats.channel_breakdown(db, site_id=site_id, days=days),
        "storage": await tracking.track_storage_stats(db, site_id=site_id),
    }


@router.get("/stats/entries", summary="内容表现排行（带可解释理由）")
async def stats_entries(
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    min_pv: int = Query(default=1, ge=0),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    items = await cms_stats.entry_performance(
        db, site_id=current_site_id() or 1, days=days, limit=limit, min_pv=min_pv
    )
    return {"items": items, "days": days, "count": len(items)}


@router.get("/stats/entries/{entry_id}", summary="单篇效果明细下钻")
async def stats_entry_detail(
    entry_id: int,
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """从排行下钻到单篇：站内趋势、来源渠道、外部平台表现一次返回。

    站点归属不匹配或条目已删除时返回 404，不暴露其他站点内容。
    """
    site_id = current_site_id() or 1
    detail = await cms_stats.entry_detail(
        db, site_id=site_id, entry_id=entry_id, days=days
    )
    if detail is None:
        raise HTTPException(404, "内容不存在或不属于当前站点")
    return detail


@router.get("/stats/insights", summary="效果回填结论：低效内容 / 零流量 / 主题权重")
async def stats_insights(
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """这三个列表就是「数据说了算」的全部产出。

    - ``low_performers``：有流量但没人读完 → 改标题或改开头
    - ``dead_content``：发布很久零访问 → 没分发出去，不是内容问题
    - ``topics``：哪类主题实际表现好 → 下一篇写什么
    """
    site_id = current_site_id() or 1
    return {
        "low_performers": await cms_stats.low_performers(db, site_id=site_id, days=days),
        "dead_content": await cms_stats.dead_content(db, site_id=site_id, days=7),
        "topics": await cms_stats.topic_weights(db, site_id=site_id, days=max(days, 90)),
    }


@router.post("/stats/refresh", summary="手动重算汇总")
async def stats_refresh(
    days: int = Query(default=7, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """口径调整后重算历史。汇总表是「整天覆盖写」，重复执行安全。"""
    result = await cms_stats.aggregate_range(db, days=days)
    synced = await cms_stats.sync_view_count(db)
    return {**result, "view_count_synced": synced}


@router.post("/stats/import", summary="导入第三方统计数据")
async def stats_import(
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """接入百度统计 / GA / 人工表的统一入口。

    ``{"source": "baidu", "rows": [{"entry_id": 1190, "date": "2026-10-29",
    "pv": 120, "uv": 88, ...}]}``

    外部数据与自建埋点并存（不同 source），不互相覆盖。两边口径本来就
    不一样，合并只会得到一个谁都不认的数字。
    """
    source = str(payload.get("source") or "")
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "rows 不能为空")
    if source not in ("baidu", "ga", "manual"):
        raise HTTPException(400, "source 必须是 baidu / ga / manual")
    try:
        return await cms_stats.import_external_stats(db, rows=rows, source=source)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/stats/tracking-setup", summary="埋点接入指引")
async def tracking_setup(
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """给运营看的接入说明。技术细节藏在这里，页面上只显示要复制的那一行。"""
    # 域名与站点都按当前实例/当前站点拼，别写死某个环境（自建站也会看这个指引）
    base = (get_settings().PUBLIC_BASE_URL or "").rstrip("/")
    site_id = current_site_id() or 1
    snippet = f'<script src="{base}/api/v1/public/track.js" data-site="{site_id}" defer></script>'
    return {
        "snippet": snippet,
        "notes": [
            "把这段放到官网模板 </head> 前，全站一次即可，不用改业务代码。",
            "内容 ID 会自动按 URL 里的 slug 反查，不需要在模板里写 meta 标签。",
            "需要手动指定内容时，用 data-entry=\"1214\" 或 <meta name=\"cms-entry-id\" content=\"1214\">。",
            "要统计线索转化，在提交成功的回调里调 window.cmsTrack.convert('lead', 1)。",
            "数据在「内容效果」页查看，明细留在 cms_track_events，保留 90 天。",
        ],
        "events": list(tracking.EVENT_TYPES),
        "quota_per_ip_per_day": tracking.IP_DAILY_QUOTA,
    }


@router.get("/stats/production", summary="内容生产与分发总览")
async def stats_production(
    days: int = Query(default=7, ge=1, le=90),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """一屏看：产量、AI 用量、采集、推送、工作流。

    这一页不替代「内容效果」——它回答的是「机器今天干了多少活」，
    而不是「读者看了多少」。两者口径分开，避免用一个数字解释两种问题。
    """
    # asyncpg 绑定 interval 参数只认 timedelta，字符串会 500
    interval = timedelta(days=int(days))

    entry_rows = (
        await db.execute(
            text(
                """
                SELECT status, COUNT(*) AS n
                FROM cms_entries
                WHERE deleted_at IS NULL
                GROUP BY status
                """
            )
        )
    ).all()
    new_in_window = (
        await db.execute(
            text(
                "SELECT COUNT(*) AS n FROM cms_entries "
                "WHERE deleted_at IS NULL AND created_at >= NOW() - (:interval)::interval"
            ),
            {"interval": interval},
        )
    ).scalar() or 0

    push_rows = (
        await db.execute(
            text("SELECT status, COUNT(*) AS n FROM cms_seo_push_queue GROUP BY status")
        )
    ).all()

    ai_rows = (
        await db.execute(
            text(
                """
                SELECT kind, COUNT(*) AS n, COALESCE(SUM(cost), 0) AS cost
                FROM cms_ai_generations
                WHERE created_at >= NOW() - (:interval)::interval
                GROUP BY kind
                ORDER BY n DESC
                """
            ),
            {"interval": interval},
        )
    ).all()

    wf_rows = (
        await db.execute(
            text("SELECT status, COUNT(*) AS n FROM cms_workflow_runs GROUP BY status")
        )
    ).all()

    collect_pending = (
        await db.execute(
            text("SELECT COUNT(*) AS n FROM collect_items WHERE status = 'pending'")
        )
    ).scalar() or 0

    return {
        "days": days,
        "entries": {r.status: r.n for r in entry_rows},
        "new_in_window": int(new_in_window),
        "push": {r.status: r.n for r in push_rows},
        "ai": [
            {"kind": r.kind, "count": r.n, "cost": float(r.cost or 0)} for r in ai_rows
        ],
        "workflow": {r.status: r.n for r in wf_rows},
        "collect_pending": int(collect_pending),
    }


@router.get("/stats/channel-metrics", summary="外部平台效果（抖音/小红书/公众号）")
async def stats_channel_metrics(
    days: int = Query(default=30, ge=1, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """平台卡片 + 内容排行一次返回。

    与 ``/stats/overview`` 刻意分开：那边是站内 PV/UV 口径（自建埋点采的），
    这边是平台后台的曝光/互动口径。两边数字本来就不一样，合在一个响应里
    最容易被人当成同一个「流量」来加总。
    """
    site_id = current_site_id() or 1
    return await cms_stats.channel_metrics_overview(
        db, site_id=site_id, days=days, limit=limit
    )


@router.post("/stats/channel-metrics", summary="补录/导入外部平台效果数据")
async def stats_channel_metrics_import(
    payload: dict[str, Any] = Body(...),
    db: AsyncSession = Depends(get_db),
    user: auth_models.User = Depends(get_current_user),
) -> dict[str, Any]:
    """按「平台 × 内容 × 日期」覆盖写入。

    ``{"source": "manual", "rows": [{"platform": "抖音", "stat_date":
    "2026-12-14", "title": "标题", "曝光": "1.2万", "点赞": 320, ...}]}``

    只有标题没有 entry_id 也能用：后端按标题反查条目，查不到就记成账号级
    （entry_id=0），不会把数字挂到别的内容上。
    """
    rows = payload.get("rows")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "rows 不能为空")
    source = str(payload.get("source") or "manual")
    try:
        return await cms_stats.upsert_channel_metrics(
            db, rows=rows, source=source, site_id=current_site_id() or 1
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
